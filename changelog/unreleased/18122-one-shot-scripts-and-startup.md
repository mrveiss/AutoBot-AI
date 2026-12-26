---
type: fix
scope: knowledge
issue: 18122
---
Startup no longer reports the knowledge base ready, or starts the system knowledge import, when it failed to initialise. The knowledge inspection scripts no longer start a background data upgrade that their exit would interrupt.
