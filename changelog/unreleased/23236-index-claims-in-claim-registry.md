---
type: refactor
scope: coordination
issue: 23236
---
The codebase index now takes its per-source claims through the shared claim registry, which gained fenced claims. Key names and values are unchanged, so claims already held stay valid across the update.
