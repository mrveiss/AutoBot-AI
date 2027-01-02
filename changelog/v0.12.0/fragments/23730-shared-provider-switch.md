---
type: fix
scope: backend
issue: 23730
---
The LLM provider switch now applies to requests, not only to the status routes. It is one setting shared by all backend workers, kept until cleared with `DELETE /api/llm/switch`, and it survives a restart. A request that names no provider goes to the switched one; if that provider is unavailable or the setting cannot be read, the request fails instead of going elsewhere, unless an operator configured a fallback for the switched provider. The background calls that always use an Ollama model (rolling and pre-compact summaries, the chat summarize endpoint, the failsafe agent's local tiers, the code generator, the orchestrator's startup check) stay on Ollama: while a switch is set or cannot be read, Ollama serves them or they fail. The context overflow summary is not among them yet.

The main chat turn now honours the LLM provider switch. It posts to Ollama, so while the switch points to another provider, or cannot be read, the turn is refused with that reason instead of running on Ollama. A switch to Ollama with a model uses that model when the request named none. Command interpretations, internal subagents and turns resumed after an approval post nothing under such a switch either. The chat API shows the switch's own failure message, and conversation summaries stay on Ollama.
