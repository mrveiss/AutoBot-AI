---
type: fix
scope: ci
issue: 17674
---
The nightly branch cleanup keeps a merged branch whose last commit time it cannot read, and says so, instead of treating it as old enough to delete. Each deletion line now shows the last commit date it acted on.
