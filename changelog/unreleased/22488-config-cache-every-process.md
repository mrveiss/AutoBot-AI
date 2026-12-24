---
type: fix
scope: config
issue: 22488
---
Clearing the config cache now reaches every API and worker process within a few seconds, not only the process that served the request; when Redis does not accept the clear, the request fails and says that only one process was cleared. Reading a config value inside the running server no longer waits for Redis: the value in memory is used and refreshed in the background.
