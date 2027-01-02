---
type: fix
scope: llm
issue: 23916
---
An Ollama `gpu_endpoint` written as `host:port` is now used, and `LLMService` and the adapter registry dial the same address from `config.yaml` as chat. In shell scripts a variable the caller set outranks `.env`, a server that answers with an HTTP error is not reported healthy, and a local server is started on the address the backend dials. A `gpu_endpoint` that is a bind-all address is ignored with a warning, and credentials in an Ollama address are masked in logs and in the data given to hooks.
