"""
Ollama LLM Provider (local, via OpenAI-compatible /v1 endpoint)
"""
from typing import Dict, List, Optional, Generator
from openai import OpenAI
from .base import LLMProvider
from .openai_client import CLIENT_READ_TIMEOUT, build_client
from raven_ai_agent.api import retry  # TASKS-490 A5

# TASKS-475b ruling 2: Ollama takes no key and none is read. The OpenAI SDK
# refuses an empty key and reads OPENAI_API_KEY from the environment when
# given None, so it gets this fixed placeholder, which is not a secret.
NO_KEY = "ollama"


class OllamaProvider(LLMProvider):
    """Local Ollama provider through its OpenAI-compatible /v1 API"""
    name = "ollama"
    DEFAULT_MODEL = "qwen2.5:7b"

    def __init__(self, settings: Dict):
        super().__init__(settings)
        # TASKS-472 E.4: the base URL comes from AI Agent Settings only. There
        # is no site-config value and no built-in host to fall back to: an
        # unset URL is a configuration error, not a reason to call elsewhere.
        base_url = (settings.get("ollama_base_url") or "").strip()
        if not base_url:
            raise ValueError("Ollama base URL not configured. Set AI Agent Settings.ollama_base_url.")
        # TASKS-475e ruling 5: nothing from OPENAI_* env.
        self.client = build_client(OpenAI, NO_KEY, base_url)
        self.default_model = settings.get("ollama_model") or self.DEFAULT_MODEL

    def chat(
        self,
        messages: List[Dict],
        model: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        stream: bool = False
    ) -> str:
        model = model or self.default_model
        response = retry.call(
            lambda attempt: self.client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                stream=False,
                timeout=attempt.httpx_timeout(CLIENT_READ_TIMEOUT),
            ),
            self.settings,
        )
        return response.choices[0].message.content

    def chat_stream(
        self,
        messages: List[Dict],
        model: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000
    ) -> Generator[str, None, None]:
        model = model or self.default_model
        stream = retry.call(
            lambda attempt: self.client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                stream=True,
                timeout=attempt.httpx_timeout(CLIENT_READ_TIMEOUT),
            ),
            self.settings,
        )
        for chunk in stream:
            if chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content

    def get_default_model(self) -> str:
        return self.default_model
