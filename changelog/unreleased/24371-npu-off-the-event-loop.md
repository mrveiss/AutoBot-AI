---
type: fix
scope: npu
issue: 24371
---
The Windows NPU worker tokenizes and runs inference in threads, so `/health` and other requests are answered while a model works. One call runs per model at a time, and at most `performance.max_concurrent_tasks` in all. OpenVINO devices are listed once, at start; a device that appears or goes is seen after a restart of the worker.
