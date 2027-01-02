---
type: fix
scope: npu
issue: 24465
---
The NPU pages of the server manager say "Takes no tasks" beside the state of a worker that lists no kind of task. A worker too old to send the list is shown as before. The list is the one the worker sent at its last detection: use "Refresh Status" after an update of the worker. The main backend believes a list for `AUTOBOT_NPU_TASK_TYPES_TTL_SECONDS` (ten minutes) and then sends the worker a task again, until a health check reads a new list.
