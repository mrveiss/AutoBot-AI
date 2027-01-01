---
type: perf
scope: backend, slm
issue: 18118
---
Several lists and bulk actions no longer send one database query per row: expiring certificates, fleet sync jobs, top errors, role code marking, node role checks, the setup wizard, canvas autosave, goal and company trees, backlog reorder, template tags, share adoption and code pattern extraction.
