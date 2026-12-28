---
type: feat
scope: security
issue: 22005
---
The audit log's hash chain is now verified on a schedule: new rows every hour and the whole chain daily. Its last entry is also published outside the table every minute, so rows deleted from the end are detected once their entry has been published. A failed check is recorded as an `audit.integrity_failed` event, counted in the metrics and raises an alert; it never blocks an operation. Further alerts report when no clean check has finished for too long. The audit integrity result is shared between server processes.
