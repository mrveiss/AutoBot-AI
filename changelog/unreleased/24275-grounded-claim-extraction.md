---
type: fix
scope: knowledge
issue: 24275
---
Grounding requests now call the language model to extract claims, so they use model time. A failed extraction is reported as claim_extraction_failed instead of no claims.
