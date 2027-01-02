---
type: fix
scope: infrastructure
issue: 19389
---
The MCP tracker now has its own named Redis database, `mcp_tracker` (number 12), takes its endpoint, password, TLS and database numbers from the shared settings, and its installers run again from any directory. Run the installer again after updating, otherwise the tracker stops and names the missing setting. Data it wrote earlier stays in the audit database, is not shown by the tracker (which logs a warning) and is not moved automatically. An installation with a single `AUTOBOT_REDIS_DB_<NAME>=12` override now has it refused: that database goes back to its `redis-databases.yaml` number, with a `Refused Redis database override` warning in the log of each process that reads it.
