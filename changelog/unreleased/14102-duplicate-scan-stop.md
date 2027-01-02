---
type: fix
scope: analytics
issue: 14102
---
A duplicate-code scan that is still running when the backend shuts down is told to stop. A stopped scan is reported as unfinished, not as a result.
