---
type: fix
scope: redis
issue: 24624
---
A quiet Redis subscription stays connected, and all subscribers wait for messages through one helper. A subscription that gets no answer is connected again, and a renewed subscription reloads or clears once where that applies.
