"""
Claude (Anthropic) LLM Provider
https://docs.anthropic.com/

Models:
- claude-3-5-sonnet-20241022 - Best balance of speed/intelligence
- claude-3-opus-20240229 - Most capable
- claude-3-haiku-20240307 - Fastest, most affordable
"""

import frappe
from typing import Dict, List, Optional, Generator
from .base import LLMProvider
from ._secrets import resolve_secret
from raven_ai_agent.api import retry  # TASKS-490 A5

try:
    from anthropic import Anthropic
    ANTHROPIC_AVAILABLE = True
except ImportError:
    ANTHROPIC_AVAILABLE = False


# TASKS-490 A5: the anthropic SDK's default read timeout (600 s); each
# attempt asks min(this, the budget left).
CLIENT_READ_TIMEOUT = 600.0


def _http_client():
    """The SDK's own default client (when it has one) with the certifi CA
    context (TASKS-490 A9, 485 m3)."""
    from raven_ai_agent.providers import transport

    transport.quiet_sdk_logs()
    try:
        import anthropic

        cls = anthropic.DefaultHttpxClient
    except (ImportError, AttributeError):
        import httpx

        cls = httpx.Client
    return cls(verify=transport.ca_context())


class ClaudeProvider(LLMProvider):
    """
    Anthropic Claude Provider
    
    Features:
    - Constitutional AI (safety-focused)
    - 200K context window
    - Excellent reasoning and coding
    - Tool use / function calling
    """
    
    name = "claude"
    
    MODELS = {
        "claude-3-5-sonnet-20241022": "Best balance - recommended",
        "claude-3-opus-20240229": "Most capable, slower",
        "claude-3-haiku-20240307": "Fastest, cheapest",
        "claude-3-5-haiku-20241022": "Improved Haiku",
    }
    
    # Pricing per 1M tokens (USD)
    PRICING = {
        "claude-3-5-sonnet-20241022": {"input": 3.00, "output": 15.00},
        "claude-3-opus-20240229": {"input": 15.00, "output": 75.00},
        "claude-3-haiku-20240307": {"input": 0.25, "output": 1.25},
        "claude-3-5-haiku-20241022": {"input": 0.80, "output": 4.00},
    }
    
    DEFAULT_MODEL = "claude-3-5-sonnet-20241022"

    # TASKS-490 A9 (485 m1): the provider's public API, like the other
    # clients' BASE_URL (AI Agent Settings has no URL field for it).
    BASE_URL = "https://api.anthropic.com"
    
    def __init__(self, settings: Dict):
        super().__init__(settings)

        if not ANTHROPIC_AVAILABLE:
            raise ImportError("anthropic package not installed. Run: pip install anthropic")

        api_key = resolve_secret(
            settings,
            db_field="claude_api_key",
            settings_keys=("claude_api_key",),
            label="Claude API key",
        )
        self.api_key = api_key
        # TASKS-490 A5: the SDK's own retries off; api/retry.py retries.
        # TASKS-490 A9 (485 m1): an explicit base URL, so ANTHROPIC_BASE_URL
        # has no effect; (m3) the certifi CA context, not SSL_CERT_FILE.
        self.client = Anthropic(
            api_key=api_key,
            base_url=self.BASE_URL,
            max_retries=0,
            http_client=_http_client(),
        )
        # TASKS-473 F.6: an empty claude_model (AI Agent Settings always hands
        # the key, possibly None) means the default, so a request names one.
        self.default_model = settings.get("claude_model") or self.DEFAULT_MODEL
    
    def chat(
        self,
        messages: List[Dict],
        model: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000,
        stream: bool = False
    ) -> str:
        """Send chat request to Claude API"""
        model = model or self.default_model
        
        # Convert OpenAI format to Claude format
        system_prompt = ""
        claude_messages = []
        
        for msg in messages:
            if msg["role"] == "system":
                system_prompt += msg["content"] + "\n"
            else:
                claude_messages.append({
                    "role": msg["role"],
                    "content": msg["content"]
                })
        
        response = retry.call(
            lambda attempt: self.client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system_prompt.strip(),
                messages=claude_messages,
                temperature=temperature,
                timeout=attempt.httpx_timeout(CLIENT_READ_TIMEOUT),
            ),
            self.settings,
        )
        
        return response.content[0].text
    
    def chat_stream(
        self,
        messages: List[Dict],
        model: Optional[str] = None,
        temperature: float = 0.3,
        max_tokens: int = 2000
    ) -> Generator[str, None, None]:
        """Stream response from Claude"""
        model = model or self.default_model
        
        system_prompt = ""
        claude_messages = []
        
        for msg in messages:
            if msg["role"] == "system":
                system_prompt += msg["content"] + "\n"
            else:
                claude_messages.append({
                    "role": msg["role"],
                    "content": msg["content"]
                })
        
        def _open(attempt):
            # TASKS-490 A5: only opening the stream is retried.
            manager = self.client.messages.stream(
                model=model,
                max_tokens=max_tokens,
                system=system_prompt.strip(),
                messages=claude_messages,
                temperature=temperature,
                timeout=attempt.httpx_timeout(CLIENT_READ_TIMEOUT),
            )
            return manager, manager.__enter__()

        manager, stream = retry.call(_open, self.settings)
        try:
            for text in stream.text_stream:
                yield text
        finally:
            manager.__exit__(None, None, None)
    
    def get_pricing(self, model: str = None) -> Dict[str, float]:
        """Get pricing for model"""
        model = model or self.default_model
        return self.PRICING.get(model, {"input": 0, "output": 0})
    
    def get_default_model(self) -> str:
        return self.default_model
