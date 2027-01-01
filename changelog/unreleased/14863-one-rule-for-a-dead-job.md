---
type: fix
scope: slm
issue: 14863
---
A fleet sync whose work has stopped no longer blocks every later sync until the SLM restarts. When no task works on it and it has shown no progress for half an hour, it is marked as failed and the next sync starts. Fleet syncs, "update all" and the setup wizard now judge this by one shared rule: by progress, never by how long a job runs.
