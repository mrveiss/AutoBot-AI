---
type: fix
scope: llm
issue: 24603
---
An Ollama answer that stops early is no longer passed on as a complete one. The text received so far is kept and marked as incomplete, with the error when there is one, and it is not cached. Text in the final chunk is no longer dropped, and a cut answer keeps its reason, also from the cache and with a chat template.
