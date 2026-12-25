---
type: fix
scope: infrastructure
issue: 23865
---
`export_service_keys.py` writes the Redis host and port the deployment uses, and `validate-native-deployment.py` checks each service at its configured address. Both used invented addresses, as did the frontend debug tools and the Grafana, Alertmanager and metrics checks. `mtls-migrate.py` stops when no Redis address is defined instead of using an invented one.
