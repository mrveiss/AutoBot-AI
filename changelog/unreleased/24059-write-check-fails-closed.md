---
type: security
scope: company-os
issue: 24059
---

The check that keeps a sub-company out of its parent's knowledge base now refuses a write when it cannot read the companies involved. Before, an unreadable, missing or deleted company let the write through.
