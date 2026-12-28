---
type: fix
scope: backend
issue: 23428
---
Chat temperature and top_p now have one setting each, `AUTOBOT_LLM_TEMPERATURE` (default 0.7) and the new `AUTOBOT_LLM_TOP_P` (default 0.9), and every chat path reads them: the GUI chat request, the `LLMService` CHAT default and the Ollama provider. The legacy `LLM_TEMPERATURE` and `LLM_TOP_P` names still work as deprecated aliases (a deprecation warning is logged), and the `AUTOBOT_*` name wins when both are set. A value that is not a number is logged and ignored instead of failing startup. Chat requests to OpenAI-compatible providers now send top_p 0.9 by default, where they sent 1.0 before; a caller's own top_p still wins.

`/api/chat` and `/api/chat/stream` now ask for the CHAT tier, as the GUI chat path does; before, they fell to the GENERAL tier. On those two routes the default `max_tokens` rises from 1024 to 2048, temperature follows `AUTOBOT_LLM_TEMPERATURE` instead of a fixed 0.7, and top_p follows `AUTOBOT_LLM_TOP_P`. An operator who sets `AUTOBOT_LLM_TEMPERATURE` at or below `llm_cache_max_temperature` (0.3 by default) makes plain `/api/chat` turns (no thinking or reasoning-effort options) eligible for the response cache, which they never were under GENERAL; streamed turns are never cached.
