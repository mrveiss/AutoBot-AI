---
type: fix
scope: analytics
issue: 13602
---
A path outside the source's folder is refused and logged as that. Only a path that climbs out of the folder is logged as a traversal attempt.
