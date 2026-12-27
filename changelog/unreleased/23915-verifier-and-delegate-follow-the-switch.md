---
type: fix
scope: backend
issue: 23915
---
The pre-action verifier of a chat turn now uses local providers only, because the chat turn itself runs on a local model. It takes the first available one, Ollama before vLLM. It never falls back to a hosted provider: when no local provider can verify, the call is handled as any call the verifier could not read, which by default lets it run and records that it was not verified (`VERIFIER_FAIL_CLOSED=true` blocks it instead).

Where delegation is enabled, a `delegate` call is now refused, before anything starts, while the LLM provider switch is set or cannot be read. Delegation works again as soon as the switch is cleared.
