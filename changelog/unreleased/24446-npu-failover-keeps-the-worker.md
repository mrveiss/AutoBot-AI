---
type: fix
scope: npu
issue: 24446
---
A worker that fails over is no longer removed from the registry or the configuration file: only its tasks move, once for each outage, and the next health check that reaches it puts it back to work. Disabled workers and workers not checked since the backend started are left alone. A worker the health check cannot connect to is shown as offline rather than in error, its state lasts until the next check that is due, and a failed health check no longer shows the text of the exception.
Switching a worker off or on starts the count of missed checks again.
