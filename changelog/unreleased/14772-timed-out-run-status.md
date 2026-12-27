---
type: fix
scope: company-os
issue: 14772
---
A run the liveness monitor stopped is stored as `timeout`, the value every other writer uses. Rows that hold the older `timed_out` or `succeeded` keep them and are read correctly, so one such run no longer breaks the agent scorecard. The heartbeat page styles every run status.
