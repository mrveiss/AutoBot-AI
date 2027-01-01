---
type: fix
scope: npu
issue: 24450
---
The backend's routes that read and set an NPU worker's log level work: both workers now answer `/config/logging`. The Windows worker accepts a new level only when the main host signed the request, and holds it until it restarts. The container worker checks no caller, so it refuses the change. No screen calls these routes yet.
A worker that is too old for the routes is said to be.
The reason of a Windows worker that has no service key is passed on.
