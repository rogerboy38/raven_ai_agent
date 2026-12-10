"""
OpenAI LLM Provider (Refactored from original agent.py)
"""

import frappe
from typing import Dict, List, Optional, Generator
from openai import OpenAI
from .base import LLMProvider
from ._secrets import resolve_secret
from .openai_client import OPENAI_BASE_URL, CLIENT_READ_TIMEOUT, build_client
from raven_ai_agent.api import retry  # TASKS-490 A5


class OpenAIProvider(LLMProvider):
    """OpenAI API Provider"""
    
    name = "openai"
    
    MODELS = {
        "gpt-4o": "Most capable model",
        "gpt-4o-mini": "Fast and cost-effective",
        "gpt-4-turbo": "Previous generation flagship",
        "gpt-3.5-turbo": "Legacy fast model",
    }
    
    DEFAULT_MODEL = "gpt-4o-mini"
    
    def __init__(self, settings: Dict):
        super().__init__(settings)

        api_key = resolve_secret(
            settings,
            db_field="openai_api_key",
            settings_keys=("openai_api_key",),
            label="OpenAI API key",
        )
        self.api_key = api_key
        # TASKS-475e ruling 5: explicit base URL, nothing from OPENAI_* env.
        self.client = build_client(OpenAI, api_key, OPENAI_BASE_URL)
        # OpenAI's own default only when OpenAI is the provider as set and
        # `model` is empty; never a fallback from another provider.
        self.default_model = settings.get("model") or self.DEFAULT_MODEL
    
    def chat(
        self,
        messages: List[Dict],
        model: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        stream: bool = False
    ) -> str:
        model = model or self.default_model
        
        # TASKS-490 A5: connection failures and timeouts retried by the one helper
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
    
    def embed(self, text: str) -> List[float]:
        """Generate embedding using text-embedding-3-small"""
        response = retry.call(
            lambda attempt: self.client.embeddings.create(
                model="text-embedding-3-small",
                input=text,
                timeout=attempt.httpx_timeout(CLIENT_READ_TIMEOUT),
            ),
            self.settings,
        )
        return response.data[0].embedding
    
    def get_default_model(self) -> str:
        return self.default_model
