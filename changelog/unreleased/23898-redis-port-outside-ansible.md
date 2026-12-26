---
type: fix
scope: infrastructure
issue: 23898
---
A Redis port set with `AUTOBOT_REDIS_PORT` now also reaches the backend's service checks, the SLM bootstrap script and the firewall defaults script. The browser service check used Grafana's port. The firewall script also follows the configured ports of the other services; without any configuration it opens the same ports as before. The MCP tracker's scripts need `AUTOBOT_REDIS_HOST` and `AUTOBOT_REDIS_PORT`; they no longer contain an address. `validate-fixes.cjs` also needs `AUTOBOT_BACKEND_HOST` and `AUTOBOT_BACKEND_TLS_PORT`; `ssot-config.sh` sets all four, and the firewall script follows the backend's HTTPS port too. The alert recommendations no longer show unresolved variable names.
