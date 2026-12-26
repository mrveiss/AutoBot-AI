---
type: fix
scope: knowledge
issue: 18122
---
Five operator scripts with test-like names now use the shared knowledge base instead of building their own, and the construction guard now sees them and the class passed as a factory. The knowledge reindex task fails instead of reporting stats when the knowledge base does not initialise.
