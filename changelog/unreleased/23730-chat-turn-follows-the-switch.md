---
type: fix
scope: backend
issue: 23730
---
The main chat turn now honours the LLM provider switch. It posts to Ollama, so while the switch points to another provider, or cannot be read, the turn is refused with that reason instead of running on Ollama. A switch to Ollama with a model uses that model when the request named none. Command interpretations, internal subagents and turns resumed after an approval post nothing under such a switch either. The chat API shows the switch's own failure message, and conversation summaries stay on Ollama.
