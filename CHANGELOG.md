# Changelog

## TASKS-490 / TASKS-493: `get_available_providers` answer shape

`raven_ai_agent.api.agent_v2.get_available_providers` (whitelisted; AI Agent
User or System Manager). Nothing in the repository calls it.

Agent switched off, or the switch unreadable: the answer every whitelisted
API gives (`ai_settings.api_switched_off`); no setting and no secret is read.

AI Agent Settings unreadable: `ai_settings.unreadable_api_response` (one
Error Log row and its ref).

Otherwise:

```
{
  "default": <AI Agent Settings.default_provider>,
  "providers": {
    "openai":   {"name": "OpenAI",   "configured": <bool>, "models": [...]},
    "deepseek": {"name": "DeepSeek", "configured": <bool>, "models": [...]},
    "claude":   {"name": "Claude",   "configured": <bool>, "models": [...]},
    "minimax":  {"name": "MiniMax",  "configured": <bool>, "models": [...]}
  },
  "error_ref": <ref>            (only when a stored key did not decrypt)
}
```

New since TASKS-475 (second read, F4):
- `unreadable: true` on a provider whose stored key did not decrypt; that
  provider reads `configured: false`.
- `error_ref`: the ref of the one Error Log row written for the first key
  that did not decrypt.

Booleans only: no key, and no part of a key, is in the answer.
