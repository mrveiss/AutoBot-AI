---
type: fix
scope: llm
issue: 23885
---
vLLM can no longer be used through a workflow run's own settings. Its engine runs inside the server, so only the operator chooses what it loads.
