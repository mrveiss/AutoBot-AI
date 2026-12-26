---
type: fix
scope: backend
issue: 23730
---
The LLM provider switch now applies to requests, not only to the status routes. It is one setting shared by all backend workers, kept until cleared with `DELETE /api/llm/switch`, and it survives a restart. A request that names no provider goes to the switched one; if that provider is unavailable or the setting cannot be read, the request fails instead of going elsewhere, unless an operator configured a fallback for the switched provider. The main turn of the chat workflow does not follow the switch yet: it still posts to its Ollama endpoint. Where Redis is disabled by configuration, requests work as before and `POST /api/llm/switch` is refused.
