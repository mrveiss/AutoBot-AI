---
type: fix
scope: llm
issue: 23834
---
A cached AI reply is no longer reused when the same provider name points at a different server or region, or after the provider's default model has changed. Replies cached before the update are not reused.
