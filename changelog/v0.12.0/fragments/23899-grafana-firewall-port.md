---
type: fix
scope: infra
issue: 23899
---
The firewall script opens the port the monitoring Grafana listens on (`AUTOBOT_GRAFANA_PORT`, 3000 by default) instead of 3001, and only to the SLM (`AUTOBOT_SLM_HOST`), whose web server passes Grafana on. A firewall that was set up by the old script keeps 3001 open until the rule is removed by hand. Port 3001 stays the logging stack's own Grafana, which is reachable from its host only. The logging check and its README no longer show a password; it is `GRAFANA_ADMIN_PASSWORD` in `docker/.env.secrets`. Grafana reads that only when it first creates its data, so a logging stack that is older than this setting still has the old default password: change it in Grafana.
