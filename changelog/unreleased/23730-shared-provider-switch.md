---
type: fix
scope: backend
issue: 23730
---
The LLM provider switch now applies to requests, not only to the status routes. It is one setting shared by all backend workers, kept until cleared with `DELETE /api/llm/switch`, and it survives a restart. A request that names no provider goes to the switched one; if that provider is unavailable or the setting cannot be read, the request fails instead of going elsewhere, unless an operator configured a fallback for the switched provider.
