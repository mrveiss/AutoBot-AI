---
type: fix
scope: slm
issue: 22159
---
The application logs that can be read on a node are now those of the AutoBot services registered on that node, from `GET /api/monitoring/app-logs/services`, instead of a fixed list. The logs of ai-stack, npu-worker and tts-worker, which were refused as "Unknown service", can be read. An instance of a templated unit is a service of its own (`mcp-bridge@default`), so the `mcp_instance` parameter is gone. The answer says when a log file is missing or cannot be read (`log_available`), and the tail length and timeouts are `SLM_*` settings.
