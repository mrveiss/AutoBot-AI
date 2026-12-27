---
type: fix
scope: knowledge
issue: 24053
---
A long upload that is still being processed is no longer taken as lost and started a second time, and a late result of an earlier attempt can't overwrite the current one. A text that could be stored only in part now leaves an audit entry that says so.
