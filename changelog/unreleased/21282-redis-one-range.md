---
type: chore
scope: dependencies
issue: 21282
---
Every component now installs redis-py 8 from one shared range, and the shared Redis pools keep asking the server for RESP2 so replies read as before.
