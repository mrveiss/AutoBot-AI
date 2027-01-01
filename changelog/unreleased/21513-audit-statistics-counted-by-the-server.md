---
type: fix
scope: fullstack
issue: 21513
---
The audit dashboard's totals and success rate are now counted by the server over the whole audit log for the time range and filters of the Audit Logs tab, not estimated from the rows loaded on the page. Entries recorded with other words for the same thing (such as "failure" or "blocked") count as failed or denied, in the figures and in the result filter. The success rate is successes among successful, denied, failed and errored operations; "attempted" entries and outcomes that are neither are shown on their own, and no rate is shown when no operation has finished. Sign-ins that failed are recorded as failed, a cache clear is recorded as attempted until it has run, and the log table styles each row by what it counts as. If the figures cannot be read, the panel says so instead of showing zeros.
