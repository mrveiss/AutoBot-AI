---
type: fix
scope: connectors
issue: 24171
---
A connector takes its current settings and credential before each test and sync. Scheduled syncs run after a restart without opening the health page, and follow a changed interval.
