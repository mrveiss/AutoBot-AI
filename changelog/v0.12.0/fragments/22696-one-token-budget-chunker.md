---
type: refactor
scope: knowledge
issue: 22696
---
The knowledge pipeline splits text with the one shared token-budget chunker instead of a copy of it. The chunks it makes are unchanged.
