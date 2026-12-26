---
type: fix
scope: knowledge
issue: 13569
---
Reading `kb://doc/<id>` or `kb://chunk/<id>` over the knowledge MCP now returns exactly that fact, under the same visibility and quarantine rules as search, instead of the closest search match. The vector `info` operation works again, and `reindex` says plainly that it is not available.
