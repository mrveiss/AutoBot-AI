---
type: fix
scope: npu
issue: 24371
---
The Windows NPU worker tokenizes and runs inference in threads, so `/health` and other requests are answered while a model works. One call runs per model at a time, and at most `performance.max_concurrent_tasks` in all. OpenVINO devices are listed at start only, never for a request; a device that appears or goes is seen after a restart of the worker. A cancelled model load keeps its lock until it has ended, and a DirectML session is created with memory pattern off.
The device information and the pairing answer detect devices in a thread, also when none were detected at start, and once.
