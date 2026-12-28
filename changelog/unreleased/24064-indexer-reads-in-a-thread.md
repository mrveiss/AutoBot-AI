---
type: fix
scope: company-os
issue: 24064
---

The indexer of work products reads files outside the event loop, so a large file no longer holds up other requests.
