---
type: fix
scope: infrastructure
issue: 23865
---
`export_service_keys.py` writes the Redis host and port the deployment uses, and `validate-native-deployment.py` checks each service at its configured address. Both used invented addresses, as did the frontend debug tools and the Grafana, Alertmanager and metrics checks. `mtls-migrate.py` stops when no Redis address is defined instead of using an invented one. The frontend debug tools check certificates and trust the deployment's CA when `certutil` is installed, and `monitoring_system.py` no longer reports a service on another machine as down because nothing listens locally.
