---
type: refactor
scope: knowledge
issue: 17274
---
The knowledge cognifiers read model replies with the shared JSON parser, so a raw newline or a trailing comma no longer loses an extraction.
