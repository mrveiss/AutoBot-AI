---
type: fix
scope: slm
issue: 22158
---
The monitoring dashboards in the admin console now come from Grafana's own list, so all provisioned dashboards can be reached and "Open in Grafana" opens the right page instead of a 404. The Dashboards tab and the System Monitor share that list, embedded dashboards follow the console's light or dark theme, and the pages say when Grafana cannot be reached or has no dashboards. The default time range, refresh rate, height, timeout, tag and first dashboard are `VITE_SLM_GRAFANA_*` build settings.
