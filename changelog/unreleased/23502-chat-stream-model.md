---
type: fix
scope: chat
issue: 23502
---
`POST /api/chat/stream` no longer fails with "No model specified for Ollama streaming" when the client names no model. The Ollama provider now resolves a request's model in one place (`OllamaProvider._model_for`) for the chat, stream and chat-template paths: the request's model, then the provider's `default_model` setting, then the configured `DEFAULT_LLM_MODEL`. A streamed turn therefore runs on the same model as a blocking one.
