---
type: fix
scope: llm
issue: 24603
---
An Ollama answer that stops early is no longer passed on as a complete one, in the chat too, whether the model reports an error, the connection ends or a size limit is reached. The text received so far is kept and marked as incomplete, and it is not cached; an error before any text is shown as an error. Text in the final chunk is no longer dropped, and a cut answer keeps its reason, also from the cache and with a chat template. The OpenAI- and Anthropic-compatible streams end a broken-off answer with their error event and record its usage as failed, one cut by the size limit ends as a length-limited answer, and a delegated task cut off this way is reported as failed.
