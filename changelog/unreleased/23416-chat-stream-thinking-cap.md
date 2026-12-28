---
type: fix
scope: chat
issue: 23416
---
A thinking model (e.g. qwen3.5) no longer ends a reply with an empty answer: the stream processor's `LLM_MAX_CHUNKS` cap now counts only content-bearing chunks, thinking-only chunks are bounded separately by `LLM_MAX_TOTAL_CHUNKS`, and a stream cut before any answer token fails with an error reply instead of storing an empty assistant message.

`POST /api/chat/stream` now really streams: the route iterates `LLMService.stream` and sends a `chunk` event per text chunk as it arrives (it asked for a `stream_response` method that does not exist, so it always ran the blocking path), then stores the reply with the model and the token counts Ollama reported. A streamed Ollama turn is built by the same request path as a blocking one, so it sends the chat model's `num_ctx`, `think`, `keep_alive` and `num_gpu` (it sent none of them, reloading the resident model) and honours the chunk caps. `LocalLLM`'s chat payload comes from that one builder too, and a guard fails when any other module reaches the Ollama chat URL.

Ollama chat now applies the request temperature (it was sent where Ollama ignores it), and sends `num_predict` only for a max_tokens the caller set explicitly; a task default never caps a reply.
