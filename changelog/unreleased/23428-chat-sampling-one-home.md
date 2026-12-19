---
type: fix
scope: backend
issue: 23428
---
Chat temperature and top_p now have one setting each, `AUTOBOT_LLM_TEMPERATURE` (default 0.7) and the new `AUTOBOT_LLM_TOP_P` (default 0.9), and every chat path reads them: the GUI chat request, the `LLMService` CHAT default and the Ollama provider. The legacy `LLM_TEMPERATURE` and `LLM_TOP_P` names still work as deprecated aliases (a deprecation warning is logged), and the `AUTOBOT_*` name wins when both are set. A value that is not a number is logged and ignored instead of failing startup. Chat requests to OpenAI-compatible providers now send top_p 0.9 by default, where they sent 1.0 before; a caller's own top_p still wins.
