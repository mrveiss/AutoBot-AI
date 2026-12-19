---
type: fix
scope: chat
issue: 23416
---
A thinking model (e.g. qwen3.5) no longer ends a reply with an empty answer: the stream processor's `LLM_MAX_CHUNKS` cap now counts only content-bearing chunks, thinking-only chunks are bounded separately by `LLM_MAX_TOTAL_CHUNKS`, and a stream cut before any answer token fails with an error reply instead of storing an empty assistant message.
