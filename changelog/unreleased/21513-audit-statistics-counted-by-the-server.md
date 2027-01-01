---
type: fix
scope: fullstack
issue: 21513
---
The audit dashboard's totals and success rate are now counted by the server over the whole audit log for the time range and filters of the Audit Logs tab, not estimated from the rows loaded on the page. "Attempted" entries are shown on their own and are not part of the success rate, and no rate is shown when no operation has finished. If the figures cannot be read, the panel says so instead of showing zeros.
