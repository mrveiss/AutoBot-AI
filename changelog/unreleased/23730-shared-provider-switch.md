---
type: fix
scope: backend
issue: 23730
---
The LLM provider switch now applies to requests, not only to the status routes. It is one setting shared by all backend workers, kept until cleared with `DELETE /api/llm/switch`, and it survives a restart. A request that names no provider goes to the switched one; if that provider is unavailable or the setting cannot be read, the request fails instead of going elsewhere, unless an operator configured a fallback for the switched provider. The main turn of the chat workflow posts to its Ollama endpoint and is refused while the switch names another provider. The background calls that always use an Ollama model (rolling and pre-compact summaries, the chat summarize endpoint, the failsafe agent's local tiers, the code generator, the orchestrator's startup check) stay on Ollama: while a switch is set or cannot be read, Ollama serves them or they fail. The context overflow summary is not among them yet.
