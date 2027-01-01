---
type: fix
scope: backend
issue: 22121
---
The per-agent model and endpoint keys and `AUTOBOT_STORAGE_DIR` are no longer reported as unknown. The backend role no longer writes `AUTOBOT_LLM_ENDPOINT`, `AUTOBOT_LIBRARIAN_ASSISTANT_MODEL` or `AUTOBOT_LIBRARIAN_ASSISTANT_ENDPOINT`, which nothing read; a `.env` that still has one gets a warning to remove it.
