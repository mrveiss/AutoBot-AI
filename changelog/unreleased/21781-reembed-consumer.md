---
type: fix
scope: knowledge
issue: 21781
---
The consumer that re-embeds stale documents keeps draining when its batch size or interval is set to 0, starts also while Redis is away, takes up an item again when a Redis error interrupted it, and gives an item up only once. A document that changes while it is being indexed is indexed once more.
