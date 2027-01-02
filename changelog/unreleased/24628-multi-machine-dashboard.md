---
type: fix
scope: monitoring
issue: 24628
---
The multi-machine dashboard shows one row for each machine Prometheus measures, named as the SLM knows it with its roles. The scrape configuration labels each machine with `node_name` and `node_roles`. The API health dashboard shows the backend's status and the measured services. The Windows NPU health check takes the backend and Redis hosts as parameters or environment variables, and a guard refuses a fixed private address in dashboard JSON, `.ini`, `.ps1` and the built-in skills. Update All refreshes the dashboards on hosts that have them.
