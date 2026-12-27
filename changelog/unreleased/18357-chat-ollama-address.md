---
type: fix
scope: backend
issue: 18357
---
Chat now treats the loopback Ollama endpoint that `config.yaml` ships as unset and dials the configured one. An endpoint written without a scheme is accepted, and internal subagents post to the same generate URL as the chat turn.
