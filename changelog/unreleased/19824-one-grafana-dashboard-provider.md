---
type: fix
scope: monitoring
issue: 19824
---

Docker and fleet installs now use one Grafana dashboard provider file: a provisioned dashboard whose file goes away is kept, and UI edits to provisioned dashboards cannot be saved over them. The updater applies it to hosts that already have a provider file. Providers an operator added on a host are kept.
