---
type: fix
scope: slm
issue: 23461
---
Saved LLM settings (host, port, model lists, parallelism, keep-alive, flash attention, KV cache type) now reach a node on every playbook run of the `llm` role, not only when the LLM page's Apply button is pressed, so a later update or re-provision no longer renders the role defaults over what an admin saved. Stored role settings are merged into every run through one per-role provider registry in `services/role_settings.py`; a role setting named like a stored secret is refused when saved, and a secret always wins in the merge. `llm_pull_models` stays Apply-only.
