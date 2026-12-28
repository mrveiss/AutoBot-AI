---
type: fix
scope: backend
issue: 20891
---
The backend log no longer claims at every start that scheduled tasks are not registered. The check now runs when the task worker and the scheduler start, where a task that is really missing is still reported.
