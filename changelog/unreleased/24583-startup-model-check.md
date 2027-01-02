---
type: fix
scope: orchestrator
issue: 24583
---
The start-up model check no longer fails for a working thinking model: it asks with thinking switched off and accepts an answer cut at the token limit, so the orchestrator finishes initializing and blocked plans resume by themselves.
