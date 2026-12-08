---
type: feat
scope: backend
issue: 20273
pr: 22497
---
New `AUTOBOT_FALLBACK_CHAINS` setting: a JSON object mapping a primary model name to its fallback chain, for models whose names (such as `llama3.1:8b`) an `AUTOBOT_FALLBACK_CHAIN_<MODEL>` variable name cannot spell.
