---
type: refactor
scope: backend
issue: 22597
---
The robots.txt caches, endpoint discovery, the desktop VNC and fleet registry reads and the NPU availability check now share one in-flight load through the common single-flight helper. Callers waiting on a load now get its result or its failure, and a caller that is cancelled no longer stops it; one-time setup locks are not migrated.
