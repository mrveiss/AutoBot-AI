---
type: fix
scope: backend
issue: 24249
---
An approved removal of a stored key, and the clean-up of chosen facts, keep an entry that was replaced after it was checked (also #24293). An entry that is stored again while the old one is being cleaned up keeps its place in the search index, its session, its owner and its category.
