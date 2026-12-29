---
type: fix
scope: backup
issue: 24077
---
The daily knowledge backup goes on after the last day of a month. It used to stop there until the backend was restarted, while its status still said that it was running. The status now follows the backup task itself, and the time of the last backup always belongs to the result shown with it.
