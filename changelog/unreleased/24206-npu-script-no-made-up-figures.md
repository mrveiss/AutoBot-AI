---
type: fix
scope: npu
issue: 24206
---
The older NPU worker script no longer makes up utilization, temperature and power. `/health` and `/stats` report only what it counted or found, under the names the other workers use. Its simulated answers carry `"mock": true` and name no device and no confidence.
